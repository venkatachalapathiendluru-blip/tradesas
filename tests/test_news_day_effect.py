"""Yesterday close → today close news card (2026-10-13).

Pure extension of news_since_close: the existing close→open card is untouched.
The card counts market-relevant stories published in the previous session close
→ today's close window and compares the news lean against NIFTY's actual move.
"""
import datetime

import pytest
import pytz
from django.core.cache import cache

from marketdata import news_since_close as sc
from marketdata.models import NewsFlowItem

IST = pytz.timezone("Asia/Kolkata")
pytestmark = pytest.mark.real_calendar


def _at(d, h, m=0):
    return IST.localize(datetime.datetime(2026, 10, d, h, m))


@pytest.mark.parametrize("lean,move,expected", [
    ("BEARISH", None, "PENDING"),
    ("BEARISH", -0.8, "ALIGNED"),
    ("BULLISH", 0.6, "ALIGNED"),
    ("BEARISH", 0.6, "CONFLICT"),
    ("BULLISH", -0.4, "CONFLICT"),
    ("BEARISH", 0.05, "FLAT"),
    ("MIXED", 0.5, "MIXED"),
])
def test_session_verdict(lean, move, expected):
    assert sc.session_verdict(lean, move)["verdict"] == expected


def test_verified_verdict_styles():
    assert sc.session_verdict("BEARISH", -0.5)["verdict_css"] == "dn"
    assert sc.session_verdict("BULLISH", 0.5)["verdict_css"] == "up"
    assert sc.session_verdict("BEARISH", 0.5)["verdict_css"] == "warn"


def test_day_window_pre_open_trading_day():
    # Tue 13 Oct, 07:30 — window = Mon close → Tue close
    start, end = sc.day_window(_at(13, 7, 30))
    assert (start, end) == (_at(12, 15, 30), _at(13, 15, 30))


def test_day_window_after_close_trading_day():
    start, end = sc.day_window(_at(13, 20, 0))
    assert (start, end) == (_at(12, 15, 30), _at(13, 15, 30))


def test_day_window_weekend_spans_to_next_session():
    # Sat 10 Oct — window = Fri 09th close → Mon 12th close
    start, end = sc.day_window(_at(10, 10, 0))
    assert (start, end) == (_at(9, 15, 30), _at(12, 15, 30))


@pytest.mark.django_db
def test_build_day_counts_and_lean_rescored():
    cache.clear()
    rows = [
        ("Rupee hits record low as FII outflows accelerate, Nifty drops 2%", _at(12, 18, 0)),
        ("Oil prices crash, rupee at record low, FII selling intensifies", _at(12, 19, 30)),
        ("RBI cuts repo rate; foreign funds pour in on growth outlook", _at(13, 6, 45)),
        ("Sensex, Nifty rebound 1% after two days of losses", _at(13, 7, 0)),      # recap
        ("Old story published before Monday's close — must be excluded", _at(9, 14, 0)),
    ]
    for i, (t, p) in enumerate(rows):
        NewsFlowItem.objects.create(key=f"dayk{i}", title=t, url=f"http://x/{i}", source="T",
                                    published_at=p, sentiment="NEUTRAL", score=0, impact=0,
                                    is_market_relevant=False, categories=[], horizon_days=1)
    r = sc.build_day(now=_at(13, 8, 0), force=True, move_pct=-0.9)
    assert r["lean"] == "BEARISH"
    assert r["counts"]["major"] == 3
    assert r["counts"]["bearish"] == 2 and r["counts"]["bullish"] == 1
    assert r["window_label"].startswith("Mon 12 Oct 03:30 PM → Tue 13 Oct 03:30 PM")
    # Move passed in for the test → verdict comes from the lean
    assert r["move_pct"] == -0.9 and r["verdict"] == "ALIGNED"
    assert [x["title"] for x in r["latest"]] == [
        "RBI cuts repo rate; foreign funds pour in on growth outlook",
        "Oil prices crash, rupee at record low, FII selling intensifies",
        "Rupee hits record low as FII outflows accelerate, Nifty drops 2%",
    ]


@pytest.mark.django_db
def test_build_day_conflict_and_flat():
    cache.clear()
    NewsFlowItem.objects.create(key="confk", title="Rupee hits record low as FII outflows accelerate",
                                url="http://x/1", source="T", published_at=_at(12, 18, 40),
                                sentiment="NEUTRAL", score=0, impact=0, is_market_relevant=False,
                                categories=[], horizon_days=1)
    r = sc.build_day(now=_at(13, 8, 10), force=True, move_pct=0.7)
    assert r["lean"] == "BEARISH" and r["verdict"] == "CONFLICT"
    flat = sc.build_day(now=_at(13, 8, 20), force=True, move_pct=0.04)
    assert flat["verdict"] == "FLAT"