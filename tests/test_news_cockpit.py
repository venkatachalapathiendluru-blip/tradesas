"""News page option-buyer cockpit (marketdata/news_cockpit.py)."""
import datetime as dt

import pytest
import pytz

IST = pytz.timezone("Asia/Kolkata")
pytestmark = [pytest.mark.real_calendar, pytest.mark.django_db]


def _t(d, h, m=0):
    return IST.localize(dt.datetime(2026, 10, d, h, m))


SC = {"counts": {"bear": 18, "bull": 0, "major": 18}, "read": {"direction": "BEARISH"}, "gap_pct": 0.09,
      "hours": 52.9, "cues": [{"name": "Nikkei 225", "pct": -0.6, "moved": True}]}


def test_phases():
    from marketdata.news_cockpit import phase_for

    assert phase_for(_t(11, 20))[0] == "CLOSED_DAY"          # Sunday
    assert phase_for(_t(12, 8, 30))[0] == "PRE_OPEN"
    assert phase_for(_t(12, 9, 15))[0] == "LIVE"
    assert phase_for(_t(12, 15, 29))[0] == "LIVE"
    assert phase_for(_t(12, 15, 30))[0] == "POST_CLOSE"
    assert phase_for(_t(13, 2, 0))[0] == "POST_CLOSE"         # before 06:00


def test_expiry_sessions_count_today_until_its_close():
    from marketdata.news_cockpit import _expiry

    assert _expiry("NIFTY", _t(12, 8, 30)) == (dt.date(2026, 10, 13), 2)      # Mon + Tue
    assert _expiry("NIFTY", _t(12, 16, 0)) == (dt.date(2026, 10, 13), 1)      # only Tue left
    assert _expiry("NIFTY", _t(11, 20, 0)) == (dt.date(2026, 10, 13), 2)
    exp, n = _expiry("NIFTY", _t(13, 16, 0))                                   # after expiry close → next week
    assert exp > dt.date(2026, 10, 13)


def test_weekend_cockpit():
    from marketdata.news_cockpit import build

    c = build(since_close=SC, feed=[], now=_t(11, 20, 40))
    assert c["phase"] == "CLOSED_DAY" and c["title"].startswith("Weekend · next open Mon 12 Oct")
    keys = [k["k"] for k in c["cards"]]
    assert "News since the close" in keys and "Expected open" in keys and "Expiry" in keys
    assert any("Asian markets" in x for x in c["checklist"])


def test_preopen_shows_asia_and_plan():
    from marketdata.news_cockpit import build

    c = build(since_close=SC, feed=[], now=_t(12, 8, 30))
    asia = next(k for k in c["cards"] if k["k"] == "Asia now")
    assert "Nikkei -0.60%" in asia["v"]
    assert any("9:15" in x for x in c["checklist"]) and c["target_label"] == "to the open"


def test_live_lists_only_news_since_the_open_up_to_now():
    from marketdata.news_cockpit import build

    feed = [
        {"title": "before open", "published_at": _t(12, 8, 0), "sentiment": "BEARISH", "impact": 90},
        {"title": "after open", "published_at": _t(12, 10, 0), "sentiment": "BEARISH", "impact": 60},
        {"title": "later", "published_at": _t(12, 13, 0), "sentiment": "BULLISH", "impact": 70},
    ]
    c = build(since_close=SC, feed=feed, now=_t(12, 11, 0))
    assert [s["title"] for s in c["stories"]] == ["after open"]
    win = next(k for k in c["cards"] if k["k"] == "Session window")
    assert win["v"] == "Best window"
    late = build(since_close=SC, feed=feed, now=_t(12, 14, 45))
    assert next(k for k in late["cards"] if k["k"] == "Session window")["v"] == "No fresh buys"


def test_page_renders_cockpit_and_preview(client, django_user_model):
    admin = django_user_model.objects.create_superuser("ck_admin", "a@x.test", "x")
    client.force_login(admin)
    r = client.get("/marketdata/news/?at=2026-10-12T09:40")
    assert r.status_code == 200 and b"nwCockpit" in r.content and b"Market live" in r.content
