"""Tests for discord_post.py. Nothing here talks to the real Discord."""
import json
import os
import sys
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build  # noqa: E402
import discord_post as dp  # noqa: E402
from build import LEADING, MEDIOCRE, LAGGING  # noqa: E402

FAKE_HOOK = "https://discord.com/api/webhooks/123/fake-token"


class FakeResponse:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


@pytest.fixture
def posts(monkeypatch):
    """Records every request instead of sending it. Set posts.replies to control answers."""
    class Calls(list):
        replies = []

    calls = Calls()
    calls.replies = []

    def post(url, data=None, files=None, timeout=None):
        calls.append({"url": url, "data": data,
                      "files": {k: (v[0], v[1].read(), v[2]) for k, v in files.items()}})
        return calls.replies.pop(0) if calls.replies else FakeResponse(204)

    monkeypatch.setattr(dp.requests, "post", post)
    monkeypatch.setattr(dp.time, "sleep", lambda s: None)
    return calls


# ---------- small helpers ----------
@pytest.mark.parametrize("url,ok", [
    (FAKE_HOOK, True),
    ("https://discordapp.com/api/webhooks/1/x", True),
    ("  " + FAKE_HOOK + "\n", True),          # a stray space or newline from copy/paste
    ("https://example.com/api/webhooks/1/x", False),
    ("http://discord.com/api/webhooks/1/x", False),
    ("", False),
])
def test_looks_like_webhook(url, ok):
    assert dp.looks_like_webhook(url) is ok


def test_page_date_and_message_text():
    assert dp.page_date("<title>Market leadership · December 13, 2026</title>") == "December 13, 2026"
    assert dp.page_date("<title>Something else</title>") == ""
    assert dp.message_text("December 13, 2026") == "📈 **Market leadership · December 13, 2026**"
    assert dp.message_text("") == "📈 **Market leadership**"


def test_discord_post_has_no_links_or_github_name():
    text = dp.message_text("December 13, 2026").lower()
    for bad in ("http", "github", "www.", ".io", "jack"):
        assert bad not in text


# ---------- sending ----------
def test_send_posts_one_message_with_every_picture(tmp_path, posts):
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    a.write_bytes(b"AAA")
    b.write_bytes(b"BBB")
    assert dp.send(FAKE_HOOK, "hello", [a, b]) is True
    assert len(posts) == 1
    sent = posts[0]
    assert sent["url"] == FAKE_HOOK
    payload = json.loads(sent["data"]["payload_json"])
    assert payload["content"] == "hello"
    assert [x["filename"] for x in payload["attachments"]] == ["a.png", "b.png"]
    assert sent["files"]["files[0]"] == ("a.png", b"AAA", "image/png")
    assert sent["files"]["files[1]"] == ("b.png", b"BBB", "image/png")


def test_send_waits_and_retries_when_discord_says_too_fast(tmp_path, posts):
    f = tmp_path / "a.png"
    f.write_bytes(b"x")
    posts.replies = [FakeResponse(429, {"retry_after": 1.5}), FakeResponse(200)]
    assert dp.send(FAKE_HOOK, "hi", [f]) is True
    assert len(posts) == 2


def test_send_gives_up_on_a_bad_webhook(tmp_path, posts, capsys):
    f = tmp_path / "a.png"
    f.write_bytes(b"x")
    posts.replies = [FakeResponse(404, {"message": "Unknown Webhook"})]
    assert dp.send(FAKE_HOOK, "hi", [f]) is False
    assert len(posts) == 1                               # no point retrying a 404
    assert "404" in capsys.readouterr().out


def test_send_never_prints_the_secret_link(tmp_path, monkeypatch, capsys):
    f = tmp_path / "a.png"
    f.write_bytes(b"x")

    def boom(url, **kw):
        raise requests.ConnectionError(f"could not connect to {url}")

    monkeypatch.setattr(dp.requests, "post", boom)
    monkeypatch.setattr(dp.time, "sleep", lambda s: None)
    assert dp.send(FAKE_HOOK, "hi", [f]) is False
    out = capsys.readouterr().out
    assert "fake-token" not in out and "ConnectionError" in out


# ---------- main ----------
def test_main_skips_cleanly_without_a_webhook(monkeypatch, posts, capsys):
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    assert dp.main() == 0
    assert posts == []
    assert "not set" in capsys.readouterr().out


def test_main_refuses_a_link_that_is_not_discord(monkeypatch, posts, capsys):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://example.com/hook")
    assert dp.main() == 1
    assert posts == []
    out = capsys.readouterr().out
    assert "does not look like" in out and "example.com" not in out


def test_main_stops_if_the_page_was_not_built(monkeypatch, tmp_path, posts):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", FAKE_HOOK)
    monkeypatch.chdir(tmp_path)                          # no site/ here
    assert dp.main() == 1
    assert posts == []


# ---------- real screenshots (need Playwright and a browser) ----------
def fake_page(path, leaders_on_top=False, rrg=None, near=None):
    """A page made by build.render with made-up stocks, like a real daily build.
    Top leaders sit at the bottom of the page; leaders_on_top moves them back up."""
    def item(name, k):
        pct = {LEADING: 20, MEDIOCRE: 20, LAGGING: 20}
        pct[k] = 60
        return {"name": name, "n": 12, "median_1m": 1.5, "pct": pct,
                "stocks": {LEADING: [], MEDIOCRE: [], LAGGING: []}}
    sections = {k: [item(f"{k} industry {n}", k) for n in range(9)] for k in (LEADING, MEDIOCRE, LAGGING)}
    leaders = [{"symbol": f"NYSE:T{n}", "industry": f"Test Industry {n % 10}", "Perf.1M": 50 - n}
               for n in range(build.TOP_LEADERS)]        # a full list, spread over 10 industries
    page = build.render({LEADING: 500, MEDIOCRE: 300, LAGGING: 700}, sections,
                        "December 13, 2026", leaders, rrg=rrg, near=near)
    if leaders_on_top:
        start = page.index('<div class="ihead"><h2>Top leaders')
        # last row's </div>, then its industry group's </div>, then the list's </div>
        end = page.index("</div>", page.rindex('class="srow lrow', 0, page.index("<footer>"))) + len("</div></div></div>")
        block = page[start:end]
        page = page[:start] + page[end:]
        page = page.replace('<div class="ihead"><h2>Industries', block + '<div class="ihead"><h2>Industries')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")
    return path


def browser_path():
    pytest.importorskip("playwright")
    return os.environ.get("CHROMIUM_PATH") or None


def png_size(path):
    data = Path(path).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def test_screenshot_of_top_only_when_leaders_are_on_top(tmp_path):
    exe = browser_path()
    page = fake_page(tmp_path / "site" / "index.html", leaders_on_top=True)
    files = dp.take_screenshots(page, tmp_path / "shots", executable_path=exe)
    assert [f.name for f in files] == [dp.TOP_NAME]      # leaders already in the top picture
    assert png_size(files[0]) == (dp.WIDTH * 2, dp.HEIGHT * 2)


def test_leaders_get_their_own_picture_when_they_are_at_the_bottom(tmp_path):
    exe = browser_path()
    page = fake_page(tmp_path / "site" / "index.html")
    files = dp.take_screenshots(page, tmp_path / "shots", executable_path=exe)
    assert [f.name for f in files] == [dp.TOP_NAME, dp.LEADERS_NAME]
    w, h = png_size(files[1])
    # just the list (50 stocks in 3 columns, ~1400px at 2x), not the whole page (several times taller)
    assert w == dp.WIDTH * 2 and 200 < h < 2000


def test_main_end_to_end_with_fake_discord(tmp_path, monkeypatch, posts, capsys):
    exe = browser_path()
    monkeypatch.chdir(tmp_path)
    fake_page(Path("site/index.html"))
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", FAKE_HOOK)
    monkeypatch.setenv("SITE_URL", "https://someone.github.io/page/")   # must NOT end up in the post
    if exe:
        monkeypatch.setenv("CHROMIUM_PATH", exe)
    assert dp.main() == 0
    assert len(posts) == 1
    payload = json.loads(posts[0]["data"]["payload_json"])
    assert "December 13, 2026" in payload["content"]
    assert "github" not in payload["content"] and "http" not in payload["content"]
    assert posts[0]["files"]["files[0]"][1][:8] == b"\x89PNG\r\n\x1a\n"
    assert "fake-token" not in capsys.readouterr().out


# ---------- the daily workflow ----------
def test_workflow_posts_after_deploy_and_only_with_the_secret():
    wf = (ROOT / ".github/workflows/daily.yml").read_text()
    job = wf[wf.index("  discord:"):]
    assert "needs: deploy" in job
    assert "secrets.DISCORD_WEBHOOK_URL" in job
    assert "python discord_post.py" in job
    # every step after the "skipping" note only runs when the secret is there
    steps = job.split("      - ")[1:]
    assert steps[0].count("env.DISCORD_WEBHOOK_URL == ''") == 1
    assert all("env.DISCORD_WEBHOOK_URL != ''" in s for s in steps[1:])


def test_rotation_map_gets_its_own_picture(tmp_path):
    exe = browser_path()
    from test_rotation import demo_data
    page = fake_page(tmp_path / "site" / "index.html", rrg=demo_data())
    files = dp.take_screenshots(page, tmp_path / "shots", executable_path=exe)
    assert [f.name for f in files] == [dp.TOP_NAME, dp.ROTATION_NAME, dp.LEADERS_NAME]
    w, h = png_size(files[1])
    # just the map card (narrower than the page, about 700px tall at 1x), not the whole page
    assert 1600 < w <= dp.WIDTH * 2 and 1000 < h < 1800
    w2, h2 = png_size(files[2])
    assert w2 == dp.WIDTH * 2 and 200 < h2 < 2000            # leaders picture unchanged


def test_broken_rotation_map_is_skipped_not_fatal(tmp_path, monkeypatch):
    monkeypatch.setattr(dp, "MAP_WAIT_MS", 300)   # it never draws, so do not wait 10 seconds
    exe = browser_path()
    path = fake_page(tmp_path / "site" / "index.html")
    html = path.read_text().replace("<footer>", '<rotation-map data-src="nope"></rotation-map><footer>')
    path.write_text(html)
    files = dp.take_screenshots(path, tmp_path / "shots", executable_path=exe)
    assert [f.name for f in files] == [dp.TOP_NAME, dp.LEADERS_NAME]


def test_near_50sma_list_gets_its_own_last_picture(tmp_path):
    exe = browser_path()
    near = [{"symbol": f"NYSE:N{n}", "industry": f"Near Industry {n % 8}", "Perf.1M": 30 - n,
             "atr_above_sma": (n % 20) / 10} for n in range(build.TOP_LEADERS)]
    page = fake_page(tmp_path / "site" / "index.html", near=near)
    files = dp.take_screenshots(page, tmp_path / "shots", executable_path=exe)
    assert [f.name for f in files] == [dp.TOP_NAME, dp.LEADERS_NAME, dp.NEAR_NAME]
    for f in files[1:]:
        w, h = png_size(f)
        assert w == dp.WIDTH * 2 and 200 < h < 2000       # just that list, not the whole page
    assert files[1].read_bytes() != files[2].read_bytes()


def test_empty_near_list_gets_no_picture(tmp_path):
    exe = browser_path()
    page = fake_page(tmp_path / "site" / "index.html", near=[])
    files = dp.take_screenshots(page, tmp_path / "shots", executable_path=exe)
    assert [f.name for f in files] == [dp.TOP_NAME, dp.LEADERS_NAME]


def test_list_pictures_start_at_the_heading_and_end_below_the_last_row(tmp_path):
    exe = browser_path()
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    near = [{"symbol": f"NYSE:N{n}", "industry": f"Near Industry {n % 8}", "Perf.1M": 30 - n,
             "atr_above_sma": (n % 20) / 10, "ADR": 5.0} for n in range(build.TOP_LEADERS)]
    page_path = fake_page(tmp_path / "site" / "index.html", near=near)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe)
        page = browser.new_page(viewport={"width": dp.WIDTH, "height": dp.HEIGHT})
        page.goto(page_path.resolve().as_uri())
        for sel, title in ((".leaders:not(.near)", "Top leaders"), (".leaders.near", "Leaders near")):
            box = page.evaluate(dp.LEADERS_BOX_JS, sel)
            heading = page.evaluate("""(sel) => {
              let h = document.querySelector(sel).previousElementSibling;
              while (!h.classList.contains('ihead')) h = h.previousElementSibling;
              const r = h.querySelector('h2').getBoundingClientRect();
              return {top: r.top + scrollY, text: h.querySelector('h2').textContent};}""", sel)
            last = page.evaluate("""(sel) => {const rs = document.querySelectorAll(sel + ' .srow');
              return rs[rs.length - 1].getBoundingClientRect().bottom + scrollY;}""", sel)
            assert heading["text"].startswith(title)
            assert box["top"] <= heading["top"]           # the title is inside the picture
            assert box["bottom"] >= last                  # so is the last row
        browser.close()
