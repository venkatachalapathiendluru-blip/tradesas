"""War Room engine-bias labelling off-hours (marketdata/engine_bias_context.py)."""
import datetime as dt

import pytest
import pytz

from marketdata.engine_bias_context import build, last_session

IST = pytz.timezone("Asia/Kolkata")
pytestmark = pytest.mark.real_calendar


def _t(d, h, m=0):
    return IST.localize(dt.datetime(2026, 10, d, h, m))


def test_live_market_returns_none():
    assert build("BULLISH", "BEARISH", {"direction": "GAP_DOWN"}, _t(12, 11)) is None


def test_last_session():
    assert last_session(_t(12, 4, 44)) == dt.date(2026, 10, 9)     # Mon pre-open → Fri
    assert last_session(_t(12, 16, 0)) == dt.date(2026, 10, 12)    # Mon after close → Mon
    assert last_session(_t(11, 20, 0)) == dt.date(2026, 10, 9)     # Sunday → Fri


def test_bullish_engine_against_bearish_news_is_a_conflict():
    c = build("BULLISH", "BEARISH", {"direction": "FLAT", "predicted_move": 0.16}, _t(12, 4, 44))
    assert c["as_of"] == "Fri 09 Oct close" and c["conflict"]
    assert "news since the close leans bearish" in c["against"]


def test_agreeing_evidence_is_not_a_conflict():
    c = build("BEARISH", "BEARISH", {"direction": "GAP_DOWN", "predicted_move": -0.4}, _t(12, 16, 30))
    assert c["as_of"] == "today's close" and not c["conflict"]
    assert "gap-down open (-0.40%)" in c["since"]


def test_gap_against_engine_is_a_conflict():
    c = build("BEARISH", None, {"direction": "GAP_UP", "predicted_move": 0.5}, _t(12, 8, 0))
    assert c["conflict"] and "gap-up" in c["against"]


def test_next_open_wording():
    assert build("BULLISH", None, None, _t(12, 4, 44))["opens"] == "today at 9:15 AM"
    assert build("BULLISH", None, None, _t(12, 16, 0))["opens"] == "tomorrow at 9:15 AM"
    assert build("BULLISH", None, None, _t(10, 12, 0))["opens"] == "Mon 12 Oct at 9:15 AM"   # Saturday
