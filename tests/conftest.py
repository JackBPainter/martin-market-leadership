"""Shared test setup: no test ever asks the real Yahoo for earnings dates."""
import pytest
import yfinance as yf


class NoEarnings:
    def __init__(self, symbol):
        self.calendar = {}


@pytest.fixture(autouse=True)
def fake_earnings(monkeypatch):
    monkeypatch.setattr(yf, "Ticker", NoEarnings)
