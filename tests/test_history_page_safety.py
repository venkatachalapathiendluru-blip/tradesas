"""Session History page safety fixes (2026-10-14).

Pins: default redirect to 1 year, CSV export of the full filtered set,
staff-only sync/backfill, summary_api login + real signals (no fabricated
trade plan) + era-aware expiry/DTE, playbook stats independent of the
sentiment filter, and era-aware expiry tagging on table rows.
"""

import csv
import datetime as dt
import io
from unittest import mock

import pytest
import pytz
from django.contrib.auth.models import User
from django.test import Client

from marketdata.models import MarketRecord

# Spans the NIFTY expiry switch (Thursday weekly → Tuesday weekly from
# 2025-09-01): Thu 2025-08-28 and Tue 2025-09-02 are expiries, Tue 2025-08-26
# and Thu 2025-09-04 are not. Data runs past the last expiry used so the
# holiday rollback never lands on the final stored day.
START, END = dt.date(2025, 8, 18), dt.date(2025, 9, 12)
CLOSES = [24800, 24950, 24700, 24900, 24650, 24400, 24550, 24300, 24600, 24450,
          24700, 24500, 24800, 24750, 25000, 24900, 25100, 25050, 25200, 25150]


def _seed(index="NIFTY"):
    d, i, prev, made = START, 0, 24700.0, []
    while d <= END:
        if d.weekday() < 5:
            c = float(CLOSES[i % len(CLOSES)])
            o = prev + (60 if i % 3 == 0 else -40)
            MarketRecord.objects.create(
                index=index, date=d, interval="1d", open=o,
                high=max(o, c) + 80, low=min(o, c) - 70, close=c,
                points=round(c - prev, 2), vix=13.5 + (i % 4),
            )
            made.append(d)
            prev, i = c, i + 1
        d += dt.timedelta(days=1)
    return made


@pytest.fixture(autouse=True)
def _market_closed():
    with mock.patch("marketdata.views._is_market_open_ist", return_value=False):
        yield


@pytest.fixture(autouse=True)
def _test_env():
    from django.test.utils import setup_test_environment

    try:
        setup_test_environment()  # response.context needs the instrumented renderer
    except RuntimeError:
        pass


@pytest.fixture
def staff_client(db):
    c = Client()
    c.force_login(User.objects.create_superuser("hist_staff", "s@example.test", "pw12345!"))
    return c


@pytest.fixture
def user_client(db):
    c = Client()
    c.force_login(User.objects.create_user("hist_user", "u@example.test", "pw12345!"))
    return c


def _body(resp):
    if getattr(resp, "streaming", False):
        return b"".join(resp.streaming_content).decode("utf-8")
    return resp.content.decode("utf-8")


# ── page routing ────────────────────────────────────────────────────────

def test_no_params_redirects_to_one_year(user_client):
    r = user_client.get("/marketdata/history/")
    assert r.status_code == 302
    assert "filter=1year" in r["Location"]


@pytest.mark.parametrize("flt", ["all", "1year"])
def test_period_filters_render(user_client, flt):
    _seed()
    r = user_client.get(f"/marketdata/history/?index=NIFTY&filter={flt}")
    assert r.status_code == 200


# ── CSV export ──────────────────────────────────────────────────────────

def test_csv_export_full_filtered_set(user_client):
    dates = _seed()
    r = user_client.get("/marketdata/history/?index=NIFTY&filter=all&export=csv")
    assert r.status_code == 200
    assert r["Content-Type"].startswith("text/csv")
    assert "NIFTY_session_history_" in r["Content-Disposition"]
    rows = list(csv.reader(io.StringIO(_body(r))))
    header, data = rows[0], [x for x in rows[1:] if x]
    assert header[:4] == ["Date", "Weekday", "Expiry", "Open"]
    assert "VIX Implied Move" in header and "Provisional" in header
    assert len(data) == len(dates)  # all pages, not just the first 25
    got = [x[0] for x in data]
    assert got == sorted(got, reverse=True)  # newest first
    assert set(got) == {d.isoformat() for d in dates}


def test_csv_export_respects_date_range(user_client):
    _seed()
    r = user_client.get(
        "/marketdata/history/?index=NIFTY&filter=all&date_from=2025-08-25&date_to=2025-08-29&export=csv"
    )
    rows = [x for x in csv.reader(io.StringIO(_body(r))) if x][1:]
    assert [x[0] for x in rows] == [
        "2025-08-29", "2025-08-28", "2025-08-27", "2025-08-26", "2025-08-25"
    ]


# ── staff-only writes ───────────────────────────────────────────────────

def test_non_staff_cannot_trigger_sync(user_client):
    r = user_client.post("/marketdata/history/?index=NIFTY&filter=all", {"update_data": "1"})
    assert r.status_code == 403
    assert r.json() == {"error": "Staff only"}


def test_non_staff_cannot_bulk_backfill(user_client):
    with mock.patch("threading.Thread") as th:
        r = user_client.post("/marketdata/bulk-backfill/", {"index": "NIFTY", "years": 15})
    assert r.status_code == 403
    assert r.json() == {"error": "Staff only"}
    th.assert_not_called()


# ── summary_api ─────────────────────────────────────────────────────────

def test_summary_api_requires_login(db):
    _seed()
    r = Client().get("/marketdata/summary_api?index=NIFTY&date=2025-09-02")
    assert r.status_code in (302, 401, 403)
    if r.status_code == 302:
        assert "login" in r["Location"]


def test_summary_api_signals_no_fabricated_plan(user_client):
    from accounts.models import TradeSignal

    _seed()
    sig = TradeSignal.objects.create(
        index="NIFTY", direction="CE", confidence="HIGH", confidence_score=78,
        spot=24600, atm=24600, strike=24600, entry_lo=120.0, entry_hi=130.0,
        target1=165.0, target2=200.0, stop_loss=95.0, vix=14, pcr=1.0,
        outcome="WIN_T1", pnl_pct=31.4,
    )
    ist = pytz.timezone("Asia/Kolkata")
    TradeSignal.objects.filter(pk=sig.pk).update(
        generated_at=ist.localize(dt.datetime(2025, 9, 2, 10, 35))
    )
    j = user_client.get("/marketdata/summary_api?index=NIFTY&date=2025-09-02").json()
    assert "trade_plan" not in j
    assert len(j["signals"]) == 1
    s = j["signals"][0]
    assert s["time"] == "10:35"
    assert s["direction"] == "CE" and s["strike"] == 24600
    # TradeSignal.save caps intraday stops on create — compare to what is stored.
    sig.refresh_from_db()
    assert s["entry_lo"] == 120.0 and s["stop_loss"] == float(sig.stop_loss)
    assert s["target1"] == 165.0 and s["target2"] == 200.0
    assert s["outcome"] == "WIN_T1" and s["outcome_label"]
    assert s["pnl_pct"] == 31.4
    for k in ("P", "R1", "R2", "R3", "S1", "S2", "S3"):
        assert k in j["pivot"]
    for k in ("is_expiry", "day_range", "beat_implied", "vix_daily_move"):
        assert k in j


def test_summary_api_signals_note_when_none(user_client):
    _seed()
    j = user_client.get("/marketdata/summary_api?index=NIFTY&date=2025-08-27").json()
    assert j["signals"] == []
    assert j.get("signals_note")


@pytest.mark.parametrize("day,is_exp", [
    ("2025-09-02", True),    # Tue — NIFTY weekly expiry from Sep 2025
    ("2025-08-26", False),   # Tue — still the Thursday era
    ("2025-08-28", True),    # Thu — last Thursday-era weekly expiry
    ("2025-09-04", False),   # Thu — no longer an expiry
])
def test_summary_api_expiry_is_era_aware(user_client, day, is_exp):
    _seed()
    j = user_client.get(f"/marketdata/summary_api?index=NIFTY&date={day}").json()
    assert j["is_expiry"] is is_exp
    if is_exp:
        assert j["dte"] == 0
        assert j["expiry_date"] == day
    else:
        assert j["dte"] > 0


def test_summary_api_dte_counts_to_cycle_expiry(user_client):
    _seed()
    j = user_client.get("/marketdata/summary_api?index=NIFTY&date=2025-08-26").json()
    assert j["expiry_date"] == "2025-08-28" and j["dte"] == 2


# ── playbook + row flags ────────────────────────────────────────────────

def test_buyer_insights_ignore_sentiment_filter(user_client):
    _seed()
    a = user_client.get("/marketdata/history/?index=NIFTY&filter=all").context["buyer"]
    b = user_client.get("/marketdata/history/?index=NIFTY&filter=all&sentiment=bearish").context["buyer"]
    assert a is not None
    assert a == b


def test_is_expiry_week_is_era_aware(user_client):
    _seed()
    ctx = user_client.get("/marketdata/history/?index=NIFTY&filter=all").context
    flags = {r.date.isoformat(): r.is_expiry_week for r in ctx["records"]}
    assert flags["2025-09-02"] is True
    assert flags["2025-08-28"] is True
    assert flags["2025-08-26"] is False
    assert flags["2025-09-04"] is False


# ── weekday view (2026-10-19): every Monday of the period, on one page ──────

def _row_dates(resp):
    return [r.date for r in resp.context["records"]]


def test_weekday_view_lists_only_that_day_on_one_page(user_client):
    made = _seed()
    r = user_client.get("/marketdata/history/?index=NIFTY&filter=all&day=monday")
    assert r.status_code == 200
    mondays = [d for d in made if d.weekday() == 0]
    assert sorted(_row_dates(r)) == mondays
    story = r.context["day_story"]
    assert story["day"] == "Monday"
    # the first seeded day (a Monday) has no previous close, so it is not in the stats
    assert made[0].weekday() == 0 and story["n"] == len(mondays) - 1
    assert 'id="dayStory"' in _body(r)


def test_weekday_combines_with_date_range(user_client):
    _seed()
    r = user_client.get("/marketdata/history/?index=NIFTY&day=monday&date_from=2025-09-01&date_to=2025-09-12")
    assert _row_dates(r) == [dt.date(2025, 9, 8), dt.date(2025, 9, 1)]


def test_weekday_view_shows_more_than_a_page(user_client, monkeypatch):
    """No 25-row pagination in a weekday view."""
    d = dt.date(2025, 1, 6)  # Monday
    for i in range(30):
        MarketRecord.objects.create(index="NIFTY", date=d + dt.timedelta(weeks=i), interval="1d",
                                    open=24000, high=24100, low=23900, close=24000 + i, points=1, vix=14)
    r = user_client.get("/marketdata/history/?index=NIFTY&filter=all&day=monday")
    assert len(_row_dates(r)) == 30


def test_legacy_weekday_filter_still_works(user_client):
    made = _seed()
    r = user_client.get("/marketdata/history/?index=NIFTY&filter=tuesday")
    assert sorted(_row_dates(r)) == [d for d in made if d.weekday() == 1]
    assert r.context["day"] == "tuesday" and r.context["filter_option"] == "all"


def test_period_links_keep_the_weekday(user_client):
    _seed()
    html = _body(user_client.get("/marketdata/history/?index=NIFTY&filter=all&day=friday"))
    assert "&filter=1year&day=friday" in html.replace("&amp;", "&")


def test_weekday_view_moves_use_previous_session_not_previous_monday(user_client):
    """21 Sep 2026: a Monday was measured against the previous Monday (−1.53%) instead of Friday (+0.29%)."""
    made = _seed()
    r = user_client.get("/marketdata/history/?index=NIFTY&filter=all&day=monday")
    closes = {x.date: float(x.close) for x in MarketRecord.objects.filter(index="NIFTY", interval="1d")}
    for rec in r.context["records"]:
        prev = max((d for d in made if d < rec.date), default=None)
        if prev:
            assert float(rec.points) == pytest.approx(closes[rec.date] - closes[prev])
