"""Shared test setup. Tests never use the real internet, never ask the real
Yahoo or Nasdaq for earnings dates, and always find the browser."""
import os
import sys
from pathlib import Path

import pytest
import yfinance as yf

# Any real download fails at once instead of hanging for minutes. Port 9 on this
# computer has nothing listening, so every web request is refused straight away.
for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ[name] = "http://127.0.0.1:9"
for name in ("NO_PROXY", "no_proxy"):
    os.environ[name] = "localhost,127.0.0.1"

# Claude's cloud computers keep the browser here. Anywhere else this does nothing.
CLOUD_BROWSER = "/opt/pw-browsers/chromium"
if not os.environ.get("CHROMIUM_PATH") and os.path.exists(CLOUD_BROWSER):
    os.environ["CHROMIUM_PATH"] = CLOUD_BROWSER

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build  # noqa: E402

REAL_NASDAQ_EARNINGS = build.nasdaq_earnings


class NoEarnings:
    def __init__(self, symbol):
        self.calendar = {}


@pytest.fixture(autouse=True)
def fake_earnings(monkeypatch):
    monkeypatch.setattr(yf, "Ticker", NoEarnings)
    monkeypatch.setattr(build, "nasdaq_earnings", lambda today, days=None, get=None: {})
    monkeypatch.setattr(build, "reset_yahoo_session", lambda: None)
    monkeypatch.setattr(build.time, "sleep", lambda s: None)
