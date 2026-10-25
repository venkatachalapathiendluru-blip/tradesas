"""Open-outlook track record (marketdata/open_outlook_log.py)."""
import datetime as dt

import pytest
import pytz

IST = pytz.timezone("Asia/Kolkata")
pytestmark = pytest.mark.django_db


def _row(**kw):
    from marketdata.models import OpenOutlookLog

    base = dict(index="NIFTY", session_date=dt.date(2026, 10, 9), window_start=IST.localize(dt.datetime(2026, 10, 8, 15, 30)),
                logged_at=IST.localize(dt.datetime(2026, 10, 9, 9, 10)), news_lean="BEARISH", implied_gap_pct=0.11,
                gap_call="FLAT")
    base.update(kw)
    return OpenOutlookLog.objects.create(**base)


def test_gap_call_bands():
    from marketdata.open_outlook_log import gap_call

    assert gap_call(0.15) == "UP" and gap_call(-0.2) == "DOWN" and gap_call(0.1) == "FLAT" and gap_call(None) == ""


def test_grade_gap_and_lean():
    from marketdata.open_outlook_log import grade

    # Real 9 Oct NIFTY: prev 22231.8, open 22316.8 (+0.38%), 10:15 22480.7 (+1.12%)
    r = grade(_row(), {"prev_close": 22231.8, "open": 22316.8, "p1015": 22480.7, "close": 22520.45})
    assert r.status == "GRADED" and r.open_gap_pct == 0.38 and r.move_1015_pct == 1.12
    assert r.gap_call_ok is False          # called FLAT, opened UP
    assert r.lean_ok is False              # leaned BEARISH, 10:15 was +1.12%
    assert r.gap_error == 0.27
    r2 = grade(_row(session_date=dt.date(2026, 10, 8), news_lean="BEARISH", implied_gap_pct=-0.25, gap_call="DOWN"),
               {"prev_close": 100.0, "open": 99.7, "p1015": 99.5, "close": 99.0})
    assert r2.gap_call_ok is True and r2.lean_ok is True


def test_mixed_lean_is_not_graded_and_missing_data_flagged():
    from marketdata.open_outlook_log import grade

    r = grade(_row(news_lean="MIXED"), {"prev_close": 100.0, "open": 100.5, "p1015": 101.0, "close": 101.0})
    assert r.lean_ok is None and r.gap_call_ok is False
    r2 = grade(_row(session_date=dt.date(2026, 10, 7)), None)
    assert r2.status == "NO_DATA"


@pytest.mark.real_calendar
def test_log_session_only_before_the_open_and_idempotent(monkeypatch):
    from marketdata import open_outlook_log as ol
    from marketdata.models import OpenOutlookLog

    snap = {"window_start": IST.localize(dt.datetime(2026, 10, 9, 15, 30)), "news_lean": "BEARISH", "bull_count": 0,
            "bear_count": 18, "major_count": 18, "bull_weight": 0.0, "bear_weight": 50.0, "claude_share": 1.0,
            "implied_gap_pct": 0.09, "gap_call": "FLAT", "read_direction": "BEARISH", "read_text": "x", "top_stories": []}
    monkeypatch.setattr(ol, "_snapshot", lambda ix, at, **k: dict(snap))
    assert ol.log_session(IST.localize(dt.datetime(2026, 10, 12, 9, 10))) == 3
    assert ol.log_session(IST.localize(dt.datetime(2026, 10, 12, 9, 12))) == 3
    assert OpenOutlookLog.objects.filter(session_date=dt.date(2026, 10, 12)).count() == 3
    assert ol.log_session(IST.localize(dt.datetime(2026, 10, 12, 9, 20))) == 0      # after the open
    assert ol.log_session(IST.localize(dt.datetime(2026, 10, 11, 9, 10))) == 0      # Sunday


def test_grade_pending_waits_until_1020(monkeypatch):
    from marketdata import open_outlook_log as ol

    r = _row(session_date=dt.date(2026, 10, 12))
    monkeypatch.setattr(ol, "session_prices", lambda ix, d: {"prev_close": 100.0, "open": 100.2, "p1015": 100.4, "close": 100.5})
    assert ol.grade_pending(IST.localize(dt.datetime(2026, 10, 12, 10, 0))) == 0
    assert ol.grade_pending(IST.localize(dt.datetime(2026, 10, 12, 10, 25))) == 1
    r.refresh_from_db()
    assert r.status == "GRADED" and r.lean_ok is False


def test_track_record_stats():
    from marketdata.open_outlook_log import grade, track_record

    for i, (lean, p1015) in enumerate([("BEARISH", 99.0), ("BEARISH", 101.0), ("MIXED", 100.5), ("BULLISH", 101.0)]):
        r = _row(session_date=dt.date(2026, 10, 1) + dt.timedelta(days=i), news_lean=lean, implied_gap_pct=0.2, gap_call="UP")
        grade(r, {"prev_close": 100.0, "open": 100.3, "p1015": p1015, "close": p1015}).save()
    t = track_record("NIFTY")
    assert t["graded"] == 4 and t["lean_n"] == 3 and t["lean_hit"] == 67 and t["lean_skipped"] == 1
    assert t["gap_hit"] == 100 and t["gap_mae"] == 0.1


def test_pages_render(client, django_user_model):
    from marketdata.open_outlook_log import grade

    grade(_row(), {"prev_close": 22231.8, "open": 22316.8, "p1015": 22480.7, "close": 22520.45}).save()
    client.force_login(django_user_model.objects.create_user("tr_user", password="x"))
    r = client.get("/marketdata/news/track-record/?index=NIFTY")
    assert r.status_code == 200 and b"Open call track record" in r.content and b"nw-tr-tbl" in r.content
    assert client.get("/marketdata/news/track-record/?index=BAD").status_code == 200


def test_lean_is_also_graded_at_the_close_and_one_sidedness_counted():
    """21 Oct 2026 NIFTY: bearish lean, +0.26 % at 10:15 (wrong), −0.34 % at the
    close (right). The record shows both, and a lean stuck on one side."""
    from marketdata.open_outlook_log import grade, track_record

    for i, (p1015, close) in enumerate([(100.26, 99.66), (99.0, 98.0), (101.0, 101.5)]):
        r = _row(session_date=dt.date(2026, 10, 1) + dt.timedelta(days=i), notes="No intraday data for this session")
        grade(r, {"prev_close": 100.0, "open": 100.5, "p1015": p1015, "close": close}).save()
        assert r.notes == ""                                   # stale failure note cleared
    t = track_record("NIFTY")
    assert t["lean_hit"] == 33 and t["lean_close_hit"] == 67 and t["lean_close_n"] == 3
    assert t["lean_side"] == "BEARISH" and t["lean_side_n"] == t["lean_sides_n"] == 3


def test_bottom_line_says_when_the_lean_has_no_edge():
    from marketdata.views import _lean_record_note, _news_bottom_line

    rec = {"lean_side": "BEARISH", "lean_side_n": 11, "lean_sides_n": 11, "lean_close_hit": 48}
    note = _lean_record_note(rec)
    assert note == ("Track record: the news lean was bearish on 11 of 11 logged sessions, right 48% "
                    "by the close — background, not a direction.")
    assert _lean_record_note(dict(rec, lean_sides_n=5)) == ""                       # too few sessions
    assert _lean_record_note({"lean_side": "BEARISH", "lean_side_n": 6, "lean_sides_n": 10,
                              "lean_close_hit": 70}) == ""                           # two-sided and right
    sc = {"lean": "BEARISH", "mode": "OVERNIGHT", "read": {"direction": "BEARISH", "text": "News leans bearish."}}
    b = _news_bottom_line({"phase": "PRE_OPEN"}, sc, {}, {}, {}, record=rec)
    assert b["text"].startswith("News leans bearish. Track record:")
    assert _news_bottom_line({"phase": "PRE_OPEN"}, sc, {}, {}, {})["text"] == "News leans bearish."
