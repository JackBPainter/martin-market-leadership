"""Post a screenshot of today's page to a Discord channel.

Runs after the daily build has published the page. It opens site/index.html
in a headless browser, takes a picture of the top of the page (what a
desktop browser shows before scrolling) and sends it to a Discord webhook.
If the Top leaders list is further down, it gets a picture of its own,
and so do the Sector Rotation Map and the Leaders near the 50 SMA list
when the page has them.

The webhook link is a secret: it comes from the DISCORD_WEBHOOK_URL
environment variable (a GitHub Actions secret) and is never printed.
No webhook set -> nothing is posted and the run still succeeds.

Run:  python discord_post.py            (after python build.py)
"""
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

PAGE = Path("site/index.html")
SHOT_DIR = Path("discord-shots")
MAP_WAIT_MS = 10_000   # how long to wait for the Sector Rotation Map to draw
TOP_NAME = "market-leadership-top.png"
LEADERS_NAME = "top-leaders.png"
NEAR_NAME = "leaders-near-50sma.png"
ROTATION_NAME = "sector-rotation.png"
WIDTH, HEIGHT = 1180, 1000   # the top of the page, as a desktop browser shows it
THEME = "dark"               # Discord is mostly dark, so the picture matches
# The search box, theme button and the map's buttons and slider mean nothing in a picture.
HIDE_CSS = (".tools,.rrg-tfs,.rrg-help,.rrg-play,.rrg-slider{visibility:hidden}"
            ".lnote .tools{display:none}")   # no empty gap where the Export buttons were

WEBHOOK_PREFIXES = ("https://discord.com/api/webhooks/",
                    "https://discordapp.com/api/webhooks/",
                    "https://ptb.discord.com/api/webhooks/",
                    "https://canary.discord.com/api/webhooks/")


def looks_like_webhook(url):
    return bool(url) and url.strip().startswith(WEBHOOK_PREFIXES)


def page_date(page_html):
    """'December 13, 2026' from the page's <title>, or '' if it isn't there."""
    m = re.search(r"<title>Market leadership · ([^<]+)</title>", page_html)
    return m.group(1).strip() if m else ""


def message_text(date_text):
    # No links on purpose: the page address would show whose GitHub it is.
    return f"📈 **Market leadership · {date_text}**" if date_text else "📈 **Market leadership**"


# Finds the Top leaders list (and its heading) and says where it is on the page.
LEADERS_BOX_JS = """(sel) => {
  const list = document.querySelector(sel || '.leaders:not(.near)');
  if (!list) return null;
  // Start at the list's own heading (the nearest .ihead above it), whatever
  // sits in between (such as the key line), so the title is never cut off.
  let head = list.previousElementSibling;
  while (head && !head.classList.contains('ihead')) head = head.previousElementSibling;
  // End below the list's last row, including anything that hangs past the box.
  let bottom = list.getBoundingClientRect().bottom;
  list.querySelectorAll('.srow').forEach(r => { bottom = Math.max(bottom, r.getBoundingClientRect().bottom); });
  const a = (head || list).getBoundingClientRect();
  return {top: a.top + scrollY, bottom: bottom + scrollY};
}"""


def take_screenshots(page_path=PAGE, out_dir=SHOT_DIR, executable_path=None):
    """Save the top of the page, the Sector Rotation Map (when the page has one)
    and the Top leaders list when it is lower down.
    Returns the saved files in that order."""
    from playwright.sync_api import sync_playwright   # only needed here

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    saved = [out_dir / TOP_NAME]
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=executable_path)
        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=2)
        # Pick the theme before the page's own script runs.
        page.add_init_script(f"try{{localStorage.setItem('theme','{THEME}')}}catch(e){{}}")
        page.goto(Path(page_path).resolve().as_uri())
        page.add_style_tag(content=HIDE_CSS)
        page.screenshot(path=str(saved[0]))   # just what fits on screen, not the whole page
        if page.locator("rotation-map").count():
            card = page.locator("rotation-map .rrg")
            try:
                card.locator(".rrg-s").first.wait_for(timeout=MAP_WAIT_MS)   # drawn, at the latest session
                saved.append(out_dir / ROTATION_NAME)
                card.screenshot(path=str(saved[-1]))
            except Exception as e:                        # noqa: BLE001
                print(f"No rotation map picture today ({type(e).__name__}).")
                if saved[-1].name == ROTATION_NAME:
                    saved.pop()
        box = page.evaluate(LEADERS_BOX_JS, ".leaders:not(.near)")
        if box and box["bottom"] > HEIGHT:     # not (fully) in the first picture
            top = max(box["top"] - 20, 0)
            clip = {"x": 0, "y": top, "width": WIDTH, "height": box["bottom"] + 24 - top}
            saved.append(out_dir / LEADERS_NAME)
            page.screenshot(path=str(saved[-1]), full_page=True, clip=clip)
        near = page.evaluate(LEADERS_BOX_JS, ".leaders.near")   # Leaders near the 50 SMA
        if near:
            top = max(near["top"] - 20, 0)
            clip = {"x": 0, "y": top, "width": WIDTH, "height": near["bottom"] + 24 - top}
            saved.append(out_dir / NEAR_NAME)
            page.screenshot(path=str(saved[-1]), full_page=True, clip=clip)
        browser.close()
    return saved


def send(webhook_url, text, files, tries=3):
    """One Discord message with every picture attached. Returns True if Discord accepted it."""
    payload = {"content": text,
               "attachments": [{"id": n, "filename": Path(f).name} for n, f in enumerate(files)]}
    for attempt in range(tries):
        handles = [open(f, "rb") for f in files]
        try:
            form = {f"files[{n}]": (Path(f).name, h, "image/png") for n, (f, h) in enumerate(zip(files, handles))}
            r = requests.post(webhook_url.strip(), data={"payload_json": json.dumps(payload)},
                              files=form, timeout=60)
        except requests.RequestException as e:
            # The error text can contain the link, so only say what kind of error it was.
            print(f"Could not reach Discord ({type(e).__name__}).")
            r = None
        finally:
            for h in handles:
                h.close()
        if r is not None and r.status_code < 300:
            return True
        if r is not None and r.status_code == 429 and attempt < tries - 1:   # too fast, wait and retry
            try:
                wait = float(r.json().get("retry_after", 2))
            except ValueError:
                wait = 2
            time.sleep(min(wait, 30))
            continue
        if r is not None:
            print(f"Discord said no: HTTP {r.status_code} {r.text[:200]}")
        if r is None and attempt < tries - 1:
            time.sleep(2)
            continue
        return False
    return False


def main():
    url = os.environ.get("DISCORD_WEBHOOK_URL", "")
    if not url.strip():
        print("DISCORD_WEBHOOK_URL is not set, so nothing was posted to Discord.")
        return 0
    if not looks_like_webhook(url):
        print("DISCORD_WEBHOOK_URL does not look like a Discord webhook link "
              "(it should start with https://discord.com/api/webhooks/). Nothing was posted.")
        return 1
    if not PAGE.exists():
        print(f"{PAGE} is missing - run build.py first.")
        return 1
    files = take_screenshots(executable_path=os.environ.get("CHROMIUM_PATH") or None)
    text = message_text(page_date(PAGE.read_text(encoding="utf-8")))
    if not send(url, text, files):
        return 1
    print(f"Posted {len(files)} screenshot(s) to Discord.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
