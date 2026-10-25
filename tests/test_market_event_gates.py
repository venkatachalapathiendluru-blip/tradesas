"""Market-event protections on the trading path (2026-10-14).

With migration accounts.0035 unapplied, every MarketEvent query raised and both
consumers below failed OPEN (no event-day blackout, no score penalty). These
tests run the real ORM queries against the migrated test schema.
"""
import datetime as dt
from unittest import mock

import pytest

pytestmark = pytest.mark.event_gate

from accounts.market_events import get_today_event_risk, get_upcoming_events
from accounts.models import MarketEvent

TODAY = dt.date(2026, 10, 15)


def _event(severity, event_type="RBI_MPC", release_time=None, day=TODAY):
    return MarketEvent.objects.create(date=day, event_type=event_type, title=f"{event_type} {severity}",
                                      severity=severity, release_time=release_time)


@pytest.mark.django_db
def test_lookup_reads_release_time_column():
    created = _event("HIGH", release_time=dt.time(10, 0))     # the test DB also holds the seeded calendar
    assert MarketEvent.objects.get(pk=created.pk).release_time == dt.time(10, 0)
    list(get_upcoming_events(7))                                # the lookup query must not raise


@pytest.mark.django_db
@pytest.mark.parametrize("severity,penalty", [("HIGH", 20), ("MEDIUM", 12), ("LOW", 5)])
def test_event_penalty_by_severity(severity, penalty):
    _event(severity)
    risk = get_today_event_risk(TODAY)
    assert risk["has_event"] and risk["severity"] == severity and risk["score_penalty"] == penalty


@pytest.mark.django_db
def test_no_event_no_penalty():
    risk = get_today_event_risk(TODAY)
    assert not risk["has_event"] and risk["score_penalty"] == 0


@pytest.mark.django_db
def test_worst_severity_drives_the_penalty():
    _event("LOW", "OTHER")
    _event("HIGH", "US_FED")
    assert get_today_event_risk(TODAY)["score_penalty"] == 20


def _gate():
    from autotrade.services import buyer_protection as bp

    real = get_today_event_risk
    with mock.patch.object(bp, "_latest_vix", return_value=14.0), \
         mock.patch("accounts.market_events.get_today_event_risk", lambda *a, **k: real(TODAY)):
        return bp.iv_event_entry_gate()


@pytest.mark.django_db
def test_high_impact_event_day_blocks_auto_entries():
    _event("HIGH", "RBI_MPC")
    ok, why = _gate()
    assert not ok and "event blackout" in why


@pytest.mark.django_db
@pytest.mark.parametrize("severity", ["MEDIUM", "LOW"])
def test_lower_severity_does_not_block(severity):
    _event(severity)
    assert _gate() == (True, "")


@pytest.mark.django_db
def test_no_event_does_not_block():
    assert _gate() == (True, "")


# ── Production entry path: Celery execute_auto_trade → _legacy_execute ──────
# (Celery has no running event loop, so run_fast_execute returns [] and every
# Celery auto entry goes through _legacy_execute → pre_trade_checks.)

def _with_today(fn, *a, **k):
    from autotrade.services import buyer_protection as bp

    real = get_today_event_risk
    with mock.patch.object(bp, "_latest_vix", return_value=14.0), \
         mock.patch("accounts.market_events.get_today_event_risk", lambda *x, **y: real(TODAY)):
        return fn(*a, **k)


@pytest.mark.django_db
def test_pre_trade_checks_blocks_high_event_day():
    from autotrade.services.buyer_protection import pre_trade_checks

    _event("HIGH", "US_FED")
    ok, why = _with_today(pre_trade_checks, "NIFTY", 24000, "CE", 100.0)
    assert not ok and "event blackout" in why


@pytest.mark.django_db
def test_pre_trade_checks_event_part_allows_medium_day():
    from autotrade.services import buyer_protection as bp

    _event("MEDIUM", "US_CPI")
    with mock.patch.object(bp, "entry_chase_guard", return_value=(True, "")):
        assert _with_today(bp.pre_trade_checks, "NIFTY", 24000, "CE", 100.0) == (True, "")


@pytest.mark.django_db
def test_high_event_blackout_is_all_day_whatever_the_release_time():
    """Existing rule: HIGH → auto entries blocked all day (accounts/views.py
    event calendar, buyer_protection docstring). release_time is display-only."""
    _event("HIGH", "US_FED", release_time=dt.time(23, 30))     # after the close
    ok, why = _gate()
    assert not ok and "event blackout" in why


@pytest.mark.django_db
def test_legacy_execute_skips_every_user_on_high_event_day(django_user_model, caplog):
    import logging

    from autotrade.models import AutoTrade, AutoTradeProfile
    from autotrade.tasks import _legacy_execute

    u = django_user_model.objects.create_user("evt_user", password="x")
    AutoTradeProfile.objects.create(user=u, enabled=True, paper_mode=True, indices="NIFTY")
    _event("HIGH", "RBI_MPC")
    with caplog.at_level(logging.WARNING, logger="autotrade.tasks"):
        _with_today(_legacy_execute, "NIFTY", 24000, "CE", 100.0, 75.0, 150.0, "HIGH", "TradeSignal:1",
                    strategy_source="TREND", expiry="2026-10-20", instrument_key="NSE_FO|1", lot_size=65)
    assert AutoTrade.objects.count() == 0
    assert any("[BUYER GUARD]" in r.getMessage() and "event blackout" in r.getMessage()
               for r in caplog.records), "blocked, but not by the event gate"


@pytest.mark.django_db
def test_event_lookup_failure_blocks_auto_entries():
    """If the event calendar cannot be read the gate must not assume 'no event'
    (14 Oct 2026: a missing column silently disabled the blackout)."""
    from autotrade.services import buyer_protection as bp

    with mock.patch.object(bp, "_latest_vix", return_value=14.0), \
         mock.patch("accounts.market_events.get_today_event_risk", side_effect=RuntimeError("db error")):
        ok, why = bp.iv_event_entry_gate()
    assert not ok, "event lookup failure must block auto entries (fail closed)"
