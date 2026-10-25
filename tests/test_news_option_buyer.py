"""News page — option-buyer facts (2026-10-14): event release times relative
to the session, the War Room label when its call is WAIT, and the move the
ATM straddle is pricing."""
import datetime as dt

import pytest

from marketdata.news_cockpit import _event_line, _events, event_release


# ── event release times ─────────────────────────────────────────────────────

@pytest.mark.parametrize("etype,day,hm,when", [
    ("US_CPI", dt.date(2026, 10, 14), "18:00", "after_close"),   # US daylight time
    ("US_CPI", dt.date(2026, 12, 10), "19:00", "after_close"),   # US standard time
    ("US_FED", dt.date(2026, 12, 9), "00:30", "after_close"),    # next IST day
    ("RBI_MPC", dt.date(2026, 12, 4), "10:00", "session"),
    ("INDIA_CPI", dt.date(2026, 11, 12), "16:00", "after_close"),
])
def test_event_release(etype, day, hm, when):
    at, w = event_release(etype, day)
    assert at.strftime("%H:%M") == hm and w == when


def test_unscheduled_event_has_no_time():
    assert event_release("OTHER", dt.date(2026, 10, 14)) == (None, None)


def test_after_close_event_line_says_it_moves_tomorrow():
    line = _event_line({"title": "US CPI", "release": "6 PM IST", "when": "after_close"})
    assert "6 PM IST" in line and "tomorrow's open" in line and "size down" not in line


def test_session_event_line_keeps_the_size_down_advice():
    line = _event_line({"title": "RBI policy", "release": "10 AM IST", "when": "session"})
    assert line.startswith("Event today: RBI policy at 10 AM IST") and "size down" in line


def test_unscheduled_event_line_unchanged():
    assert _event_line({"title": "Election", "release": "", "when": None}) == \
        "Event today: Election — size down or wait for the number before buying."


@pytest.mark.django_db
def test_events_carry_release_text(monkeypatch):
    from types import SimpleNamespace

    ev = SimpleNamespace(date=dt.date(2026, 10, 14), title="US CPI", severity="MEDIUM", event_type="US_CPI")
    monkeypatch.setattr("accounts.market_events.get_upcoming_events", lambda days: [ev])
    (e,) = _events(None)
    assert e["release"] == "6 PM IST" and e["when"] == "after_close"


# ── expected move ───────────────────────────────────────────────────────────

def test_expected_move_from_straddle():
    from marketdata.views import _news_expected_move

    m = _news_expected_move(22617.5, 280.85, 145.5, 134.7)
    assert m == {"move_pts": 281, "move_pct": 1.24, "ce_cost": 145.5, "pe_cost": 134.7}


@pytest.mark.parametrize("spot,straddle", [(0, 280), (22600, 0), (None, None), ("x", 1)])
def test_expected_move_needs_real_numbers(spot, straddle):
    from marketdata.views import _news_expected_move

    assert _news_expected_move(spot, straddle) == {}


# ── War Room label ──────────────────────────────────────────────────────────

def _render_wr(w):
    import re

    from django.template.loader import get_template

    src = get_template("marketdata/news_page.html").template.source
    block = re.search(r"{% with w=war_room_check %}.*?{% endwith %}", src, re.S).group(0)
    from django.template import Context, Template

    return re.sub(r"\s+", " ", Template(block).render(Context({"war_room_check": w})))


def test_war_room_wait_with_a_side_is_not_shown_as_buy():
    html = _render_wr({"side": "PE", "action_code": "WAIT", "grade": "D", "conf_pct": 16,
                       "state": "NEWS_NEUTRAL", "at": "14:53"})
    assert "BUY PUT" not in html and "PUT setup · WAIT (grade D · 16%)" in html


def test_war_room_buy_still_shows_buy():
    html = _render_wr({"side": "PE", "action_code": "BUY_PE", "grade": "B", "conf_pct": 62,
                       "state": "ALIGNED", "at": "10:05"})
    assert "BUY PUT" in html and "setup · WAIT" not in html


def test_event_own_release_time_wins():
    at, when = event_release("OTHER", dt.date(2026, 10, 15), dt.time(11, 30))
    assert at.strftime("%H:%M") == "11:30" and when == "session"
    at, when = event_release("US_CPI", dt.date(2026, 10, 14), dt.time(19, 0))   # overrides 18:00
    assert at.strftime("%H:%M") == "19:00" and when == "after_close"


@pytest.mark.django_db
def test_release_time_saved_on_event():
    from accounts.models import MarketEvent

    MarketEvent.objects.create(date=dt.date(2026, 10, 15), event_type="OTHER", title="Policy speech",
                               severity="LOW", release_time=dt.time(12, 0))
    from accounts.market_events import get_upcoming_events  # noqa: F401  (import path used by _events)

    e = MarketEvent.objects.get(title="Policy speech")
    assert event_release(e.event_type, e.date, e.release_time)[1] == "session"


# ── expiries in "Events ahead" ───────────────────────────────────────────────

def test_expiry_events_cover_weekly_and_holiday_shift():
    from marketdata.news_cockpit import _expiry_events

    ev = {e["date"]: e for e in _expiry_events(dt.date(2026, 10, 15))}
    assert ev[dt.date(2026, 10, 15)]["title"] == "Expiry: SENSEX weekly"          # Thursday = today
    assert ev[dt.date(2026, 10, 19)]["title"] == "Expiry: NIFTY weekly (moved — holiday)"  # Tue 20 Oct is Dussehra
    assert ev[dt.date(2026, 10, 22)]["title"] == "Expiry: SENSEX weekly"
    assert max(ev) <= dt.date(2026, 10, 22)                                        # 7-day window
    assert all(e["type"] == "EXPIRY" and e["severity"] == "MEDIUM" for e in ev.values())


def test_monthly_expiries_merge_on_one_line():
    from marketdata.news_cockpit import _expiry_events

    ev = {e["date"]: e for e in _expiry_events(dt.date(2026, 10, 23))}
    m = ev[dt.date(2026, 10, 27)]
    assert m["title"] == "Expiry: NIFTY monthly · BANKNIFTY monthly" and m["severity"] == "HIGH"
    assert ev[dt.date(2026, 10, 29)]["title"] == "Expiry: SENSEX monthly"


@pytest.mark.django_db
def test_stale_seeded_expiry_rows_are_dropped(monkeypatch):
    from types import SimpleNamespace

    rows = [SimpleNamespace(date=dt.date(2026, 10, 29), title="NIFTY Monthly Expiry — Oct 2026", severity="MEDIUM",
                            event_type="EXPIRY_MONTHLY"),
            SimpleNamespace(date=dt.date(2026, 10, 14), title="US CPI", severity="MEDIUM", event_type="US_CPI")]
    monkeypatch.setattr("accounts.market_events.get_upcoming_events", lambda days: rows)
    assert [e["title"] for e in _events(None)] == ["US CPI"]


def test_expiry_event_line():
    line = _event_line({"title": "Expiry: SENSEX weekly", "type": "EXPIRY", "when": "session", "release": ""})
    assert line.startswith("Expiry: SENSEX weekly today") and "size down" not in line


def test_monthly_expiry_seed_uses_last_tuesday_holiday_adjusted():
    from accounts.market_events import _monthly_expiries_2026, event_dates

    d = {t.split("— ")[1]: dt_ for dt_, _, t, *_ in _monthly_expiries_2026()}
    assert d["Oct 2026"] == dt.date(2026, 10, 27)       # was seeded as Thu 29 Oct
    assert d["Nov 2026"] == dt.date(2026, 11, 23)       # Tue 24 Nov is a holiday
    assert all(x.weekday() in (0, 1) for x in d.values())  # Tue, or Mon when Tue is a holiday
    assert event_dates("EXPIRY_MONTHLY") == sorted(d.values())


@pytest.mark.django_db
def test_post_close_drops_todays_finished_events(monkeypatch):
    import pytz

    from marketdata import news_cockpit as nc

    ist = pytz.timezone("Asia/Kolkata")
    evs = [{"date": dt.date(2026, 10, 15), "title": "Expiry: SENSEX weekly", "type": "EXPIRY", "when": "session",
            "release": "", "severity": "MEDIUM"},
           {"date": dt.date(2026, 10, 15), "title": "US PPI", "type": "US_CPI", "when": "after_close",
            "release": "6 PM IST", "severity": "MEDIUM"}]
    monkeypatch.setattr(nc, "_events", lambda now, days=7: [e for e in evs if e["type"] != "EXPIRY"])
    monkeypatch.setattr(nc, "_expiry_events", lambda day, days=7: [e for e in evs if e["type"] == "EXPIRY"])
    eve = nc.build(index="NIFTY", now=ist.localize(dt.datetime(2026, 10, 15, 20, 48)))
    assert [e["title"] for e in eve["events_today"]] == ["US PPI"]
    pre = nc.build(index="NIFTY", now=ist.localize(dt.datetime(2026, 10, 15, 8, 30)))
    assert {e["title"] for e in pre["events_today"]} == {"Expiry: SENSEX weekly", "US PPI"}
