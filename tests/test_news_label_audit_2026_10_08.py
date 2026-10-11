"""2026-10-08 news label audit: direction, roundups, noise, NEWS signal panel."""
from unittest.mock import patch

import pytest

from marketdata.news_engine import _categories, _relevance, _score, _sectors


def _rel(title, summary=""):
    return _relevance(title, summary, tuple(_categories(title, summary)), tuple(_sectors(title, summary)))[0]


@pytest.mark.parametrize("title,label", [
    ("Global Market Today: Asian stocks drop on inflation concerns, oil gains", "BEARISH"),
    ("Wall Street ends lower, off record highs, as Treasury yields climb", "BEARISH"),
    ("Stocks in news: TCS, Adani Enterprises, Ola Electric, HCL Tech", "NEUTRAL"),
    ("Pre-market action: Here's the trade setup for today's session", "NEUTRAL"),
])
def test_direction_fixes(title, label):
    summary = "Nifty fell 0.8% on Wednesday." if "Pre-market" in title or "Stocks in news" in title else ""
    assert _score(title, summary)[0] == label


@pytest.mark.parametrize("title", [
    "Captain Smit Machchhar’s health is improving: MEA",
    "Christa Pike’s first words after surviving execution: ‘Where am I?’ attorney says",
    "Dozens of soldiers, militants and miners killed in Nigeria attacks",
    "Trump administration plans to charge international students $70,000 for work authorisation",
    "IndiGo Patna-Lucknow Flight Hit By Lightning Mid-Air, Nose Damaged; Lands Safely",
])
def test_noise_is_not_market_news(title):
    assert _rel(title) is False


@pytest.mark.parametrize("title", [
    "RBI raises repo rate to 5.5% in first hike under Governor Sanjay Malhotra",
    "Russia-Ukraine war escalates as oil supply fears rise",
    "IndiGo shares fall 4% after airline cuts guidance",
])
def test_real_market_news_stays(title):
    assert _rel(title) is True


def test_rbi_category_is_word_bounded():
    assert "RBI_POLICY" not in _categories("Herbicide maker Carbide posts loss")
    assert "RBI_POLICY" in _categories("RBI keeps repo rate unchanged")


@pytest.mark.django_db
def test_news_signal_panel_confirmation(monkeypatch):
    from marketdata import views

    monkeypatch.setattr(views, "_is_market_open_ist", lambda: True)

    class _DT(views.datetime):
        @classmethod
        def now(cls, tz=None):
            return tz.localize(views.datetime(2026, 10, 8, 11, 0))

    monkeypatch.setattr(views, "datetime", _DT)
    with patch("marketdata.secondary_signal_tasks._hour_momentum_pct", return_value=-0.3):
        assert views._news_signal_panel({"action": "BUY_PE"})["confirm"]["state"] == "yes"
    with patch("marketdata.secondary_signal_tasks._hour_momentum_pct", return_value=0.2):
        assert views._news_signal_panel({"action": "BUY_PE"})["confirm"]["state"] == "no"
