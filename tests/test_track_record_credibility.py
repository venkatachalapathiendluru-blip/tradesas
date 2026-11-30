"""Public track record — honesty + credibility measures (22 Oct 2026).

Only official calls since TRACKING_START count; every loss and open call is
shown; WAIT / duplicate / stacked signals can't inflate it; small samples
carry a warning and a 95 % Wilson range."""
import datetime as dt

import pytest
import pytz

from accounts import track_record as tr

IST = pytz.timezone("Asia/Kolkata")
DAY = dt.date(2026, 9, 15)   # a Tuesday, before the opening-window rule (irrelevant at 11:00+ anyway)


def _sig(minute, outcome="LOSS", pnl=-10.0, exit_price=90.0, index="NIFTY", direction="CE",
         source="TREND", reason="", day=DAY, resolve_after=5):
    from accounts.models import TradeSignal

    at = IST.localize(dt.datetime.combine(day, dt.time(11, 0)) + dt.timedelta(minutes=minute))
    s = TradeSignal.objects.create(
        index=index, direction=direction, strategy_source=source, confidence="HIGH", confidence_score=70,
        spot=23150, atm=23150, strike=23150, entry_lo=95, entry_hi=105, stop_loss=88, target1=135,
        target2=165, pcr=1.0, vix=14, reason=reason, outcome=outcome,
        pnl_pct=None if outcome == "PENDING" else pnl,
        exit_price=None if outcome == "PENDING" else exit_price,
        resolved_at=None if outcome == "PENDING" else at + dt.timedelta(minutes=resolve_after))
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=at)
    s.refresh_from_db()
    return s


@pytest.fixture
def official(monkeypatch):
    monkeypatch.setattr(tr, "tracking_start", lambda: dt.date(2020, 1, 1))
    monkeypatch.setattr("accounts.official_call._callable_engines", lambda: {"TREND"})


def test_wilson_interval_known_values():
    assert tr.wilson_interval(5, 10) == (23.7, 76.3)
    assert tr.wilson_interval(0, 0) == (None, None)
    lo, hi = tr.wilson_interval(10, 10)
    assert hi == 100.0 and 69 < lo < 73        # never above 100 %, still wide at n=10


def test_drawdown_and_streak_chronological():
    rows = [(10, False), (-5, True), (-7, True), (3, False), (-20, True)]
    # cumulative 10, 5, -2, 1, -19 → peak 10, trough -19
    assert tr._drawdown_and_streak(rows) == (29.0, 2, -20.0)
    assert tr._drawdown_and_streak([(-4, True)]) == (4.0, 1, -4.0)   # opening loss is drawdown


def test_sample_note():
    start = dt.date(2026, 10, 20)
    assert tr.sample_note(20, start) == "Early days: 20 calls since 20 Oct 2026 — too few to judge an edge."
    assert tr.sample_note(1, start).startswith("Early days: 1 call since")
    note = tr.sample_note(120, start, 55.0, 46.1, 63.6, 1.4)
    assert note == "120 calls since 20 Oct 2026: 55.0% won (95% range 46.1–63.6%), profit factor 1.4."
    assert "Early" not in note


@pytest.mark.django_db
def test_only_official_calls_count_and_nothing_inflates(official):
    _sig(0, "WIN_T1", 50.0, 150.0)                                    # call 1: +50 pts, win
    _sig(2, "WIN_T2", 80.0, 180.0)                                    # stacked while call 1 open → not a call
    _sig(20, "WIN_T1", 40.0, 140.0, reason="[DUP-CONTRACT #1] same")  # duplicate marker → not a call
    _sig(20, "WIN_T1", 40.0, 140.0, source="HARMONICS")               # shadow engine → not a call
    _sig(30, "LOSS", -12.0, 88.0)                                     # call 2: −12 pts
    _sig(60, "EXPIRED", -3.0, 97.0)                                   # call 3: time exit in loss = loss
    _sig(90, "EXPIRED", 4.0, 104.0, index="SENSEX")                   # call 4: time exit in profit = win
    _sig(120, "PENDING")                                              # call 5: open, never counted
    d = tr.build()
    assert d["calls"] == 5 and d["resolved"] == 4 and d["open"] == 1
    assert (d["wins"], d["losses"], d["win_rate"]) == (2, 2, 50.0)
    assert d["points_total"] == 50 - 12 - 3 + 4
    assert d["avg_win_pts"] == 27.0 and d["avg_loss_pts"] == -7.5
    assert d["avg_win_pct"] == 27.0 and d["avg_loss_pct"] == -7.5
    assert d["profit_factor"] == round(54 / 15, 2)
    assert d["max_drawdown_pts"] == 15.0                               # 50 → 35
    assert (d["worst_losing_streak"], d["worst_losing_streak_pts"]) == (2, -15.0)
    assert (d["win_rate_lo"], d["win_rate_hi"]) == tr.wilson_interval(2, 4)
    assert d["days_covered"] == 1 and d["first_day"] == d["last_day"] == DAY
    assert d["is_early"] and d["sample_note"].startswith("Early days: 4 calls since 1 Jan 2020")
    ix = {r["index"]: r for r in d["by_index"]}
    assert set(ix) == {"NIFTY", "SENSEX"}
    assert (ix["NIFTY"]["resolved"], ix["NIFTY"]["open"], ix["NIFTY"]["wins"]) == (3, 1, 1)
    assert ix["SENSEX"]["win_rate"] == 100.0 and ix["SENSEX"]["profit_factor"] is None
    # existing keys the landing page reads are still there
    for k in ("since", "calls", "resolved", "open", "wins", "losses", "win_rate", "net_pnl_pct",
              "avg_pnl_pct", "points_total", "points_avg", "sessions", "recent"):
        assert k in d


@pytest.mark.django_db
def test_wait_and_pre_tracking_signals_ignored(official, monkeypatch):
    _sig(0, "WIN_T1", 50.0, 150.0, direction="WAIT")
    monkeypatch.setattr(tr, "tracking_start", lambda: DAY + dt.timedelta(days=1))
    _sig(0, "WIN_T1", 50.0, 150.0)                                    # before TRACKING_START
    d = tr.build()
    assert d["calls"] == 0 and d["win_rate"] is None and d["max_drawdown_pts"] is None
    assert d["profit_factor"] is None and d["by_index"] == []
    assert d["sample_note"].startswith("Early days: 0 calls")


@pytest.mark.django_db
def test_display_rule_matches_signal_log(official):
    """A stored P&L beyond the ±200 % display rule is hidden on the Signal Log;
    the track record must not add it to totals either (it stays counted as a
    resolved call)."""
    _sig(0, "WIN_T2", 350.0, 450.0)
    _sig(30, "LOSS", -12.0, 88.0)
    d = tr.build()
    assert d["resolved"] == 2 and d["wins"] == 1
    assert d["net_pnl_pct"] == -12.0 and d["points_total"] == -12.0
    assert d["unpriced"] == 1


@pytest.mark.django_db
def test_signal_log_shows_credibility_block(official, admin_client):
    from django.core.cache import cache

    cache.delete(tr.CACHE_KEY)
    _sig(0, "WIN_T1", 50.0, 150.0)
    _sig(30, "LOSS", -12.0, 88.0)
    try:
        r = admin_client.get("/signal-log/")
        html = r.content.decode()
        assert r.status_code == 200
        assert "Official-call track record" in html
        assert "Early days: 2 calls since 1 Jan 2020" in html
        assert "95% range" in html and "Worst losing streak" in html
    finally:
        cache.delete(tr.CACHE_KEY)
