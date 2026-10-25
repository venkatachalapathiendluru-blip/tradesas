"""Close → open news window on the News page (2026-10-11)."""
import datetime
from unittest.mock import patch

import pytest
import pytz
from django.core.cache import cache

from marketdata import news_since_close as sc
from marketdata.models import NewsFlowItem

IST = pytz.timezone("Asia/Kolkata")
pytestmark = pytest.mark.real_calendar


def _at(d, h, m=0):
    return IST.localize(datetime.datetime(2026, 10, d, h, m))


def test_weekend_window_runs_from_friday_close_to_monday_open():
    start, end, mode = sc.window_for(_at(11, 4, 37))
    assert (start, mode) == (_at(9, 15, 30), "OVERNIGHT") and end == _at(11, 4, 37)
    assert sc.next_open(_at(11, 4, 37)) == _at(12, 9, 15)


def test_in_session_window_is_the_news_that_set_todays_open():
    start, end, mode = sc.window_for(_at(12, 11, 0))
    assert (start, end, mode) == (_at(9, 15, 30), _at(12, 9, 15), "OPENED")


def test_holiday_is_skipped_for_the_next_open():
    # Thu 01 Oct close → Fri 02 Oct is Gandhi Jayanti → next open Mon 05 Oct
    assert sc.next_open(_at(1, 20, 0)) == _at(5, 9, 15)


@pytest.mark.parametrize("title,recap", [
    ("Market wrap: ITC, TCS top gainers and losers on Nifty and Sensex on Friday", True),
    ("Sensex, Nifty rebounds over 1% after two days of losses", True),
    ("Rupee posts weekly fall despite rate hike", True),
    ("Sensex may open lower on Monday as crude rises", False),
    ("Iran's Guards say tanker exploded after hitting mine in Strait of Hormuz", False),
])
def test_session_recaps_are_recognised(title, recap):
    assert sc.is_recap(title) is recap


def test_lean_needs_a_clear_majority():
    s = lambda d, v: {"sentiment": d, "score": v}
    assert sc.news_lean([s("BEARISH", -3), s("BEARISH", -2.5), s("BULLISH", 2)])[0] == "BEARISH"
    assert sc.news_lean([s("BEARISH", -3), s("BULLISH", 2.6)])[0] == "MIXED"
    assert sc.news_lean([])[0] == "NONE"


def test_open_read_combines_news_and_global_gap():
    assert sc.open_read("BEARISH", -0.4)[0] == "BEARISH"
    assert sc.open_read("BEARISH", 0.4)[0] == "MIXED"
    assert sc.open_read("NONE", 0.5)[0] == "BULLISH"
    assert sc.open_read("NONE", 0.05)[0] == "NEUTRAL"
    assert "PE" in sc.open_read("BEARISH", 0.09)[1]


@pytest.mark.django_db
def test_build_reads_stored_rows_rescored_and_skips_recaps_and_pre_close():
    cache.clear()
    rows = [
        ("Iran's Guards say tanker exploded after hitting mine in Strait of Hormuz", _at(10, 22, 55)),
        ("US diesel prices surge 70% amid Iran war", _at(10, 22, 27)),
        ("Sensex, Nifty rebounds over 1% after two days of losses", _at(9, 17, 32)),   # recap
        ("Iran war escalates, missile strikes on Saudi oil field", _at(9, 14, 0)),     # before the close
    ]
    for i, (t, p) in enumerate(rows):
        # stored with OLD labels: neutral / not relevant — build must re-score
        NewsFlowItem.objects.create(key=f"k{i}", title=t, url=f"http://x/{i}", source="T",
                                    published_at=p, sentiment="NEUTRAL", score=0, impact=0,
                                    is_market_relevant=False, categories=[], horizon_days=1)
    with patch("marketdata.overnight_monitor.build_monitor", return_value={"implied_gap_pct": 0.09, "cues": []}):
        r = sc.build(now=_at(11, 4, 37), force=True)
    titles = [i["title"] for d in r["timeline"] for i in d["items"]]
    assert titles == ["Iran's Guards say tanker exploded after hitting mine in Strait of Hormuz",
                      "US diesel prices surge 70% amid Iran war"]
    assert r["counts"]["recap"] == 1 and r["counts"]["bear"] == 2
    assert r["lean"] == "BEARISH" and r["read"]["direction"] == "BEARISH"
    assert r["window_label"].startswith("Fri 09 Oct 03:30 PM → Mon 12 Oct 09:15 AM")
    assert [x["title"] for x in r["latest"]] == titles and r["latest"][0]["day"] == "Sat 10 Oct"


@pytest.mark.django_db
def test_story_in_the_last_minutes_before_the_close_counts_for_the_next_open():
    """21 Oct 2026: 'Ship attacked near the Strait of Hormuz' at 15:26 was left
    out of the close → open read (window started 15:30)."""
    cache.clear()
    for i, (t, p) in enumerate([
        ("US Iran war: Ship attacked near Strait of Hormuz, missile strike", _at(9, 15, 26)),   # 4 min before close
        ("Iran war escalates, missile strikes on Saudi oil field", _at(9, 15, 5)),            # 25 min — priced
    ]):
        NewsFlowItem.objects.create(key=f"late{i}", title=t, url=f"http://late/{i}", source="T",
                                    published_at=p, sentiment="NEUTRAL", score=0, impact=0,
                                    is_market_relevant=False, categories=[], horizon_days=1)
    with patch("marketdata.overnight_monitor.build_monitor", return_value={"implied_gap_pct": 0.0, "cues": []}):
        r = sc.build(now=_at(10, 10, 0), force=True)
    items = [i for d in r["timeline"] for i in d["items"]]
    assert [i["title"] for i in items] == ["US Iran war: Ship attacked near Strait of Hormuz, missile strike"]
    assert items[0]["time"] == "15:26 · before the close"
    assert r["window_label"].startswith("Fri 09 Oct 03:30 PM")
